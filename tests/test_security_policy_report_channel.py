"""SECURITY.md must name private reporting channels that work.

History: private vulnerability reporting was not enabled on this repository,
so ``/security/advisories/new`` answered 404 for external reporters, and
SECURITY.md was pinned to email-only wording (2026-10-25,
GHSA-6r57-3vhv-2wpf). Enabling private vulnerability reporting in the repo
settings is the fix tracked in issue #7231; once it is on, the advisory form
is the standard channel reporters expect, and these checks hold the policy
to naming it, with the security mailbox kept as fallback.

Merge gate: the branch carrying this test must only merge after a repo admin
has enabled private vulnerability reporting, otherwise the form link would
again point at a 404.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
POLICY = ROOT / "SECURITY.md"
ADVISORY_FORM = "https://github.com/vivekchand/clawmetry/security/advisories/new"


@pytest.fixture(scope="module")
def policy_text():
    assert POLICY.is_file(), "SECURITY.md is missing"
    text = POLICY.read_text(encoding="utf-8")
    assert text.strip(), "SECURITY.md is empty"
    return text


def test_policy_links_the_advisory_form(policy_text):
    assert ADVISORY_FORM in policy_text, (
        "SECURITY.md must link GitHub's private advisory form, the standard "
        "private reporting channel. If the form 404s, private vulnerability "
        "reporting is not enabled in the repo settings (issue #7231)."
    )


def test_policy_names_the_security_mailbox(policy_text):
    assert "security@clawmetry.com" in policy_text, (
        "SECURITY.md must name the private reporting mailbox."
    )


def test_policy_still_tells_reporters_not_to_use_a_public_issue(policy_text):
    assert re.search(r"not open a public issue", policy_text), (
        "SECURITY.md must keep telling reporters not to file a security bug "
        "as a public issue."
    )


def test_the_guard_would_fail_on_the_email_only_wording():
    """The state this change replaces, demonstrated red against the old text."""
    before = (
        "- **Report a vulnerability:** email security@clawmetry.com. GitHub's "
        "private advisory form is not enabled on this repository, so email is "
        "the private channel.\n"
    )
    assert ADVISORY_FORM not in before, "fixture no longer carries the old wording"
    assert ADVISORY_FORM in POLICY.read_text(encoding="utf-8")
