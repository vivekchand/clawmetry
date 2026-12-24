"""An npm Dependabot entry rooted under `.github/` delivers nothing on this account.

Why this exists
---------------
`.github/dependabot.yml` carries one npm entry whose `directory:` is under
`.github/`:

    - package-ecosystem: "npm"
      directory: "/.github/actions/setup-openclaw"

Every update job that entry has produced on this account has FAILED. The
updater resolves the new version and writes the files, and then the
pull-request call is refused:

    Remote response: {"errors":[{"status":400,"title":"Bad Request",
      "detail":"The request contains invalid or unauthorized changes"}]}
    Handled error whilst updating openclaw: dependency_file_not_supported

Measured on 2026-12-24 over the last 100 `dynamic` runs of this repository:
four jobs for that directory, four failures, and they are the ONLY failing
Dependabot jobs in the window.

    2026-12-22T21:36  for domutils  (SECURITY update)  failure
    2026-12-22T21:36  for hono      (SECURITY update)  failure
    2026-12-23T12:35  version update                   failure
    2026-12-24T06:35  version update                   failure

The two named `for <package>` jobs are the ones that matter. Those are
security updates, generated against real advisories and then refused at the
PR call, so no fix was ever proposed. #7169 moved the `domutils` and `hono`
pins BY HAND and cleared five high advisories -- work the entry above was
supposed to have done and silently could not.

This is not a theory about why GitHub refuses it, and the check below does not
make one. It is the recorded behaviour of this account, and the repository
had already measured the same error once before: the `/ci-node/visual-diff`
entry carries a comment recording that while that set sat at
`/.github/scripts` the entry "delivered nothing" and failed with this exact
400, which is why it was MOVED out from under `.github/`. The pip entries at
`/.github/requirements` are not affected and open pull requests normally
(#7199), so the rule is scoped to npm, where it was measured.

`/.github/actions/setup-openclaw` cannot take the same remedy: a composite
action's `package.json` has to sit beside the `action.yml` that uses it, so
relocating it is a change to six callers and to clawmetry-cloud's copy of the
action, not a move. The entry therefore stays, declared here as a known-dead
stream, and this module pins the two things that keep that honest:

  1. No NEW npm entry may be rooted under `.github/`. Without this, the next
     one is added, delivers nothing, and the only signal is a red Dependabot
     job on `main` that no required check reads.
  2. Every declared-dead directory's lockfile must still be reachable by the
     `npm audit` sweep in `supply-chain.yml`, which discovers lockfiles with
     an unrestricted `find`. Dependabot cannot FIX an advisory in that
     lockfile; the audit sweep is what still makes one visible, and it is the
     whole compensating control. If that sweep ever stops covering the path,
     the manifest goes dark in both directions at once.

Offline by design
-----------------
No network call. The failure measurements live in this docstring and in
`DEAD_NPM_DIRS` below, each recorded with the date it was taken. A directory
arriving in that list is a review decision with evidence behind it, which is
the point: a test that re-read the Dependabot run history on every PR would
go red whenever an unrelated job failed.
"""

import json
import os
import re

import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPENDABOT_YML = os.path.join(".github", "dependabot.yml")
SUPPLY_CHAIN_YML = os.path.join(".github", "workflows", "supply-chain.yml")

NPM_ECOSYSTEMS = ("npm", "npm_and_yarn")

# npm entry directories that ARE rooted under `.github/` and are declared dead:
# the entry exists, produces update jobs, and every one of them is refused at
# the pull-request call. Each entry is a measurement, not a preference.
#
#   /.github/actions/setup-openclaw
#       Measured 2026-12-24: 4 of 4 update jobs failed
#       `dependency_file_not_supported`, including the two SECURITY updates
#       for domutils and hono on 2026-12-22 whose fix #7169 then raised by
#       hand (five high advisories). Cannot be relocated: a composite action's
#       manifest must sit beside its action.yml, so the path is fixed by six
#       callers plus clawmetry-cloud's copy.
DEAD_NPM_DIRS = frozenset({"/.github/actions/setup-openclaw"})


def _read(rel_path):
    with open(os.path.join(REPO_ROOT, rel_path), encoding="utf-8") as fh:
        return fh.read()


def _updates():
    doc = yaml.safe_load(_read(DEPENDABOT_YML))
    assert isinstance(doc, dict), f"{DEPENDABOT_YML} did not parse to a mapping"
    updates = doc.get("updates")
    assert isinstance(updates, list) and updates, f"{DEPENDABOT_YML} has no updates list"
    return updates


def _npm_dirs():
    out = []
    for entry in _updates():
        if not isinstance(entry, dict):
            continue
        if entry.get("package-ecosystem") in NPM_ECOSYSTEMS:
            directory = entry.get("directory")
            assert isinstance(directory, str) and directory.startswith("/"), (
                f"npm entry has a missing or non-absolute directory: {entry!r}"
            )
            out.append(directory)
    assert out, "no npm Dependabot entries found -- the discovery below reads nothing"
    return out


def _is_under_github(directory):
    return directory == "/.github" or directory.startswith("/.github/")


def test_no_undeclared_npm_entry_is_rooted_under_github():
    """A new npm entry under `.github/` would deliver nothing. Fail here, not quietly."""
    offenders = sorted(
        d for d in _npm_dirs() if _is_under_github(d) and d not in DEAD_NPM_DIRS
    )
    assert not offenders, (
        "npm Dependabot entries rooted under .github/ are refused at the pull-request "
        "call on this account (400 'The request contains invalid or unauthorized "
        "changes', job ends dependency_file_not_supported), so they open no version "
        "updates and no SECURITY updates:\n  "
        + "\n  ".join(offenders)
        + "\n\nMove the set out from under .github/ (what /ci-node/visual-diff did), or, "
        "if the path is fixed because a composite action's manifest must sit beside its "
        "action.yml, add it to DEAD_NPM_DIRS in this module with the measurement that "
        "shows the jobs failing -- and keep its lockfile inside the npm audit sweep."
    )


def test_every_declared_dead_npm_dir_is_still_a_real_npm_entry():
    """A stale declaration hides the rule instead of recording an exception to it."""
    npm_dirs = set(_npm_dirs())
    stale = sorted(DEAD_NPM_DIRS - npm_dirs)
    assert not stale, (
        "DEAD_NPM_DIRS names directories that are no longer npm Dependabot entries; "
        "a declaration outliving its entry waives a rule nothing is asking for: "
        f"{stale}"
    )
    for directory in sorted(DEAD_NPM_DIRS):
        assert _is_under_github(directory), (
            f"{directory} is declared dead but is not under .github/; the measured "
            "refusal is scoped to npm entries under .github/, so this declaration "
            "would be excusing something it does not describe"
        )


def test_declared_dead_npm_dirs_ship_the_lockfile_the_audit_sweep_reads():
    """Dependabot cannot fix these; `npm audit` seeing them is the whole fallback."""
    for directory in sorted(DEAD_NPM_DIRS):
        lock = os.path.join(REPO_ROOT, directory.lstrip("/"), "package-lock.json")
        assert os.path.isfile(lock), (
            f"{directory} is declared a dead Dependabot stream, so the npm audit sweep "
            "in supply-chain.yml is the only thing that still reports an advisory "
            f"there -- and that sweep discovers lockfiles, but {directory}/"
            "package-lock.json does not exist"
        )
        with open(lock, encoding="utf-8") as fh:
            json.load(fh)


def test_npm_audit_sweep_still_discovers_lockfiles_under_github():
    """The sweep's `find` must not exclude the paths Dependabot cannot reach."""
    text = _read(SUPPLY_CHAIN_YML)
    finds = [
        line.strip()
        for line in text.splitlines()
        if "find" in line and "package-lock.json" in line
    ]
    assert len(finds) == 1, (
        "expected exactly one lockfile-discovery `find` in supply-chain.yml; got "
        f"{len(finds)}: {finds}"
    )
    find_cmd = finds[0]

    # The sweep deliberately skips installed trees and git internals. Anything
    # else pruned here could silently drop a declared-dead directory, which is
    # the one place an advisory has no other way to surface.
    allowed_prunes = {"*/node_modules/*", "./.git/*"}
    pruned = set(re.findall(r"-not\s+-path\s+'([^']+)'", find_cmd))
    unexpected = sorted(pruned - allowed_prunes)
    assert not unexpected, (
        "the npm audit sweep in supply-chain.yml prunes a path that is not one of the "
        f"two expected exclusions: {unexpected}. Dependabot opens nothing for "
        f"{sorted(DEAD_NPM_DIRS)}, so pruning it would leave that lockfile with no "
        "advisory signal at all. Re-check this module before narrowing the sweep."
    )

    for directory in sorted(DEAD_NPM_DIRS):
        for prune in pruned:
            assert not directory.strip("/").startswith(prune.strip("./*")), (
                f"{directory} is excluded from the npm audit sweep by `{prune}`"
            )


def _comment_block_above_entry(lines, directory_index):
    """The `#` comment block above the list item that `directory_index` belongs to.

    Walks up from the `directory:` line to the `- package-ecosystem:` line that
    opens the entry, then collects the contiguous comment run above it.
    """
    start = directory_index
    while start > 0 and not lines[start].lstrip().startswith("- "):
        start -= 1
    assert lines[start].lstrip().startswith("- package-ecosystem:"), (
        f"could not find the entry opening above line {directory_index + 1}; "
        f"walked up to: {lines[start]!r}"
    )
    top = start
    while top > 0:
        stripped = lines[top - 1].strip()
        if stripped.startswith("#") or not stripped:
            top -= 1
        else:
            break
    return "\n".join(lines[top:start])


@pytest.mark.parametrize("directory", sorted(DEAD_NPM_DIRS))
def test_dependabot_yml_records_why_a_declared_dead_entry_is_still_there(directory):
    """An entry that cannot deliver must say so ON ITSELF, where the reader looks.

    Checked against the comment block directly above the entry, not the file as a
    whole: `/ci-node/visual-diff` already records this same 400 as the reason it
    was moved, so a file-wide search passes while the entry that is ACTUALLY dead
    carries no note at all.
    """
    lines = _read(DEPENDABOT_YML).splitlines()
    anchors = [
        i
        for i, line in enumerate(lines)
        if re.match(r"\s*directory:\s*[\"\']?" + re.escape(directory) + r"[\"\']?\s*$", line)
    ]
    assert len(anchors) == 1, (
        f"expected exactly one `directory:` line for {directory} in {DEPENDABOT_YML}; "
        f"found {len(anchors)}"
    )
    block = _comment_block_above_entry(lines, anchors[0])
    for needle in ("dependency_file_not_supported", "unauthorized changes"):
        assert needle in block, (
            f"the comment block above the {directory} entry does not record the "
            f"measured refusal ({needle!r}) that makes it a dead stream. Without that "
            "note on the entry itself, it reads as coverage it does not provide -- and "
            "a note elsewhere in the file does not reach the next reader of this entry."
        )
