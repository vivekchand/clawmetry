"""A hash-pinned requirement that changes version must change its hashes.

Guards `scripts/check_pin_hash_drift.py`. The case these tests are written
around is Dependabot's `ci-scanners` group bump (#7214), which advanced six
pins in `.github/requirements/ci-litellm-proxy.txt` and left the previous
release's hash block beside them, so pip refused the install with the error
that reads as a tampered index.

These exercise the comparison directly rather than through git, so they need
no network, no token and no fetched base ref.
"""

import os
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO_ROOT, "scripts", "check_pin_hash_drift.py")

sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
check_pin_hash_drift = pytest.importorskip("check_pin_hash_drift")

A = "a" * 64
B = "b" * 64
C = "c" * 64


def test_script_exists():
    assert os.path.exists(SCRIPT), "the guard this suite covers is missing"


def test_parses_a_folded_multi_hash_pin():
    text = (
        "opentelemetry-api==1.46.1 \\\n"
        f"    --hash=sha256:{A} \\\n"
        f"    --hash=sha256:{B}\n"
        "    # via something\n"
    )
    pins = check_pin_hash_drift.parse_pins(text)
    assert pins == {"opentelemetry-api": ("1.46.1", frozenset({A, B}))}


def test_ignores_a_requirement_with_no_hashes():
    # An unpinned line is check_pip_pins.py's business, not this guard's.
    assert check_pin_hash_drift.parse_pins("flask==3.1.3\n") == {}


def test_ignores_comments_and_blank_lines():
    assert check_pin_hash_drift.parse_pins("# flask==3.1.3 --hash=sha256:" + A) == {}


def test_names_are_canonicalised():
    pins = check_pin_hash_drift.parse_pins("Python_Multipart==0.0.34 --hash=sha256:" + A)
    assert "python-multipart" in pins


def test_version_moved_with_identical_hashes_fails():
    """The #7214 shape: version advanced, hash block byte-for-byte unchanged."""
    base = {"opentelemetry-api": ("1.46.1", frozenset({A, B}))}
    head = {"opentelemetry-api": ("1.46.2", frozenset({A, B}))}
    findings = check_pin_hash_drift.compare(base, head)
    assert len(findings) == 1
    name, kind, detail = findings[0]
    assert name == "opentelemetry-api"
    assert kind == "stale-hashes"
    assert "1.46.1" in detail and "1.46.2" in detail


def test_version_moved_with_new_hashes_passes():
    base = {"opentelemetry-api": ("1.46.1", frozenset({A, B}))}
    head = {"opentelemetry-api": ("1.46.2", frozenset({C}))}
    assert check_pin_hash_drift.compare(base, head) == []


def test_hash_removed_under_a_fixed_version_fails():
    """A published release is immutable, so its digest must not be rewritten."""
    base = {"flask": ("3.1.3", frozenset({A, B}))}
    head = {"flask": ("3.1.3", frozenset({A, C}))}
    findings = check_pin_hash_drift.compare(base, head)
    assert len(findings) == 1
    assert findings[0][1] == "rewritten-hashes"


def test_hash_added_under_a_fixed_version_passes():
    """Declaring the sdist beside an existing wheel digest completes a pin."""
    base = {"flask": ("3.1.3", frozenset({A}))}
    head = {"flask": ("3.1.3", frozenset({A, B}))}
    assert check_pin_hash_drift.compare(base, head) == []


def test_unchanged_pin_passes():
    pins = {"flask": ("3.1.3", frozenset({A}))}
    assert check_pin_hash_drift.compare(pins, dict(pins)) == []


def test_a_newly_added_pin_is_not_a_finding():
    head = {"brand-new": ("1.0.0", frozenset({A}))}
    assert check_pin_hash_drift.compare({}, head) == []


def test_a_removed_pin_is_not_a_finding():
    base = {"gone": ("1.0.0", frozenset({A}))}
    assert check_pin_hash_drift.compare(base, {}) == []


def test_every_finding_names_its_package_and_reason():
    base = {"one": ("1.0", frozenset({A})), "two": ("2.0", frozenset({B}))}
    head = {"one": ("1.1", frozenset({A})), "two": ("2.1", frozenset({B}))}
    findings = check_pin_hash_drift.compare(base, head)
    assert len(findings) == 2
    for name, kind, detail in findings:
        assert name in {"one", "two"}
        assert kind == "stale-hashes"
        assert detail.strip()


def test_the_tree_itself_has_no_drift_against_its_own_head():
    """The committed tree compared against HEAD is, by construction, clean.

    This is the end-to-end path -- git plumbing, file discovery, exit code --
    on real pin sets rather than fixtures.
    """
    result = subprocess.run(
        [sys.executable, SCRIPT, "--base", "HEAD"],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    assert result.returncode == 0, result.stdout.decode("utf-8", "replace")


def test_bare_invocation_reports_and_succeeds():
    result = subprocess.run(
        [sys.executable, SCRIPT],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    assert result.returncode == 0
    assert b"hash-pinned requirement" in result.stdout


def test_the_guard_covers_the_requirements_directory():
    """A pin set that moves out of these globs stops being checked silently."""
    assert any(
        pattern.startswith(".github/requirements/")
        for pattern in check_pin_hash_drift.PIN_GLOBS
    )
    assert check_pin_hash_drift.pin_files(), "no pin sets discovered"
