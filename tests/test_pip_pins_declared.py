"""Every `pip install` this repository runs is hash-pinned, or declared.

``tests/test_action_refs_pinned.py`` carries the ``uses:`` half of the pinning
contract into the ordinary CI matrix. This is the other half: the ``pip
install`` commands those jobs run.

The gap it closes is a reporting one as much as a coverage one. OSSF Scorecard's
``Pinned-Dependencies`` probe already reports every unpinned pip command in this
repository -- but it scores them all identically, on a push-only schedule, and
it does not read ``install.sh`` or ``integrations/github-action/action.yml`` at
all. The published action is the widest of the three: its installs run in other
people's repositories with THEIR token. So "13 findings, all deliberate" and "14
findings, one of them not" look the same from the outside, and the only way to
tell them apart was to open each site and read the comment beside it.

``.github/requirements/pip-pin-exceptions.json`` writes those comments down in a
form a machine can check, and ``scripts/check_pip_pins.py`` enforces both
directions: an undeclared unpinned install fails, and a declaration that matches
nothing in the tree fails. The second half matters as much as the first -- a
stale acceptance reads as cover for whatever replaced the command it described.

Same posture as ``scripts/audit_python_pins.py`` and its
``audit-acceptance.json``: the acceptances are the point, and they are
ratcheted.
"""
from __future__ import annotations

import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

import check_pip_pins  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def _at_repo_root():
    """check_pip_pins discovers files relative to the working directory."""
    prior = os.getcwd()
    os.chdir(REPO_ROOT)
    try:
        yield
    finally:
        os.chdir(prior)


def test_discovery_finds_the_pip_commands_that_exist():
    """Guard the guard: a discovery bug makes every check below vacuous.

    The floor is deliberately well under the real count (115 at the time of
    writing) so ordinary churn does not fail it, but far enough above zero that
    a scanner which silently stopped reading `run:` blocks is caught.
    """
    records = check_pip_pins.discover()
    assert len(records) > 50, (
        f"only {len(records)} pip install sites discovered; the workflows alone "
        "have many more, so discovery is broken"
    )
    assert any(r["pinned"] for r in records), "no hash-pinned install found at all"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("        run: pip install .", "pip install ."),
        ("      - run: pip install -e .", "pip install -e ."),
        ("    name: pip install (${{ matrix.os }}, py${{ matrix.python-version }})", None),
        ("          key: pip-install-${{ hashFiles('setup.py') }}", None),
        ("          pip install --require-hashes -r reqs.txt", "          pip install --require-hashes -r reqs.txt"),
    ],
)
def test_only_a_run_key_carries_shell(line, expected):
    """`name: pip install (...)` is a step label, not an install.

    The scan is text-based rather than a yaml.safe_load because the
    `action-refs` job in supply-chain.yml installs no packages: a PyYAML
    import there would exit 1 rather than check anything. So the YAML keys it
    must not confuse for a command are pinned here instead.
    """
    assert check_pip_pins._yaml_command_text(line) == expected


def test_every_unpinned_pip_install_is_declared():
    """The ratchet. A new unpinned install is pinned, or argued for."""
    undeclared, _stale, _matched, _records = check_pip_pins.audit()
    assert not undeclared, "\n".join(
        [
            (
                "Unpinned `pip install` with no entry in "
                f"{check_pip_pins.EXCEPTIONS_PATH}:"
            ),
            *(f"  {r['file']}: {r['command']}" for r in undeclared),
            "",
            (
                "Either add `--require-hashes -r <a set in .github/requirements/>`,"
                " or declare the site with the reason a pin would defeat the job."
            ),
        ]
    )


def test_no_declaration_describes_a_command_that_is_gone():
    """A stale acceptance is worse than none: it reads as cover."""
    _undeclared, stale, _matched, _records = check_pip_pins.audit()
    assert not stale, "\n".join(
        [
            "Declared pip-pin exception matching nothing in the tree:",
            *(f"  {path}: {entry['match']!r}" for path, entry in stale),
            "",
            "The command was pinned or removed. Drop the entry, or fix `match`.",
        ]
    )


def test_every_declaration_carries_a_kind_and_a_reason():
    """An entry with no reason documents nothing and reviews nothing."""
    data = check_pip_pins.load_exceptions()
    kinds = {"code-under-test", "release-under-test", "foreign-manifest", "user-install"}
    problems = []
    for path, entries in sorted(data.get("unpinned", {}).items()):
        for entry in entries:
            if entry.get("kind") not in kinds:
                problems.append(f"{path}: {entry.get('match')!r} kind={entry.get('kind')!r}")
            elif len(entry.get("reason", "")) < 40:
                problems.append(f"{path}: {entry.get('match')!r} reason too short to be one")
    assert not problems, "\n".join(["Malformed declarations:", *problems])


@pytest.mark.parametrize(
    "command",
    [
        'echo -e "    ${GREEN}pip install --break-system-packages clawmetry${NC}"',
        'echo "  pip install --break-system-packages uv && uv pip install clawmetry"',
        'echo "::error::pip install clawmetry==1.2.3 failed after 5 attempts"',
        '"1. Is \'pip install clawmetry\' + import broken? Yank or hotfix first." \\',
    ],
)
def test_pip_text_inside_a_string_is_not_a_command(command):
    """Prose about pip is not an install, and must not need declaring.

    Each of these is real text from this repository. An earlier version split
    on `&&` without tracking quote state and read the tail of the second one as
    a command.
    """
    assert not check_pip_pins._is_pip_install(command), (
        f"prose read as a pip install: {command}"
    )


@pytest.mark.parametrize(
    "command",
    [
        "pip install -e .",
        "python -m pip install --no-cache-dir clawmetry",
        "python3.11 -m pip install --quiet .",
        '$USE_SUDO "$INSTALL_DIR/bin/pip" install --no-cache-dir clawmetry',
        '_step "Installing clawmetry" 5 $USE_SUDO "$_UV_BIN" pip install --quiet clawmetry',
        'docker exec "$C" kubectl exec -n openshell "$sb" -- pip install --quiet supervisor',
        "uv pip install clawmetry",
        "RUN pip install --no-cache-dir -e .",
    ],
)
def test_a_wrapped_pip_install_is_still_a_command(command):
    """A wrapper in front of pip does not make the install stop happening.

    `_step`, `docker exec ... --` and `$USE_SUDO "$UV"` each hide pip behind
    another command, and all three are real forms in install.sh. A positional
    rule -- "pip must be the first token" -- reported the file as covered while
    reading none of them.
    """
    assert check_pip_pins._is_pip_install(command), (
        f"real pip install not detected: {command}"
    )


def test_a_version_equality_is_not_accepted_as_a_pin():
    """`==` fixes which release, not which bytes."""
    records = check_pip_pins.discover()
    versioned = [
        r for r in records if "==" in r["command"] and check_pip_pins.PIN_FLAG not in r["command"]
    ]
    assert versioned, "expected at least one `clawmetry==` install to exist"
    assert not any(r["pinned"] for r in versioned), (
        "a `==` install was classified as hash-pinned"
    )
