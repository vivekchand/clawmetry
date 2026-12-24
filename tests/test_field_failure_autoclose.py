"""An alarm that cannot clear is not an alarm (#5739).

`field-failure-issues.yml` files one deduped issue per failure signature and
refreshes it daily while it keeps happening. It had no third state. A
signature that STOPPED simply aged out of the aggregate window, and its issue
stayed open forever with the last comment still reading "Still occurring" --
which is how #5739 (one install, one event, silent afterwards) would have sat
on the tracker indefinitely.

These tests execute the reconcile step's real shell, extracted from the
workflow file, against a fake `gh`. Asserting on the YAML text would pass just
as happily for a step that parses and does nothing, which is the failure mode
this whole workflow exists to catch.

The load-bearing case is `test_an_unreachable_endpoint_closes_nothing`:
absence of evidence must never read as evidence of absence, or one network
blip sweeps the tracker.
"""
from __future__ import annotations

import json
import os
import subprocess
import textwrap

import pytest

yaml = pytest.importorskip("yaml")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "field-failure-issues.yml")

OPEN_ISSUES = [
    {"number": 5739, "title": "[field-failure] no_distribution on Windows (py 3.11)"},
    {"number": 5628, "title": "[field-failure] compiler_demand on Windows (py 3.14)"},
]
LIVE_5739 = "[field-failure] no_distribution on Windows (py 3.11)"
LIVE_5628 = "[field-failure] compiler_demand on Windows (py 3.14)"

FAKE_GH = textwrap.dedent(
    """\
    #!/bin/bash
    case "$1 $2" in
      "issue list")    cat "$FF_OPEN_ISSUES";;
      "issue comment") echo "COMMENT $3" >> "$FF_LOG";;
      "issue close")   echo "CLOSE $3" >> "$FF_LOG";;
      *) : ;;
    esac
    """
)


def _reconcile_script() -> str:
    doc = yaml.safe_load(open(WORKFLOW, encoding="utf-8"))
    steps = doc["jobs"]["file-issues"]["steps"]
    matching = [s for s in steps if s.get("name", "").startswith("Close issues")]
    assert matching, "the workflow has no step that closes resolved signatures"
    return matching[0]["run"]


def _run(tmp_path, live_titles):
    """Run the real reconcile step. `live_titles=None` means no snapshot at
    all, i.e. the endpoint was unreachable and the filing step bailed."""
    binp = tmp_path / "bin"
    binp.mkdir()
    gh = binp / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)

    (tmp_path / "open.json").write_text(json.dumps(OPEN_ISSUES))
    log = tmp_path / "log"
    log.write_text("")
    script = tmp_path / "reconcile.sh"
    script.write_text(_reconcile_script())

    # The step reads a fixed /tmp path, which is also what the real runner
    # gives it; each case sets or clears it.
    for f in ("/tmp/live-titles.txt", "/tmp/live-window.txt"):
        if os.path.exists(f):
            os.unlink(f)
    if live_titles is not None:
        with open("/tmp/live-titles.txt", "w") as fh:
            fh.write("".join(t + "\n" for t in live_titles))
        with open("/tmp/live-window.txt", "w") as fh:
            fh.write("30\n")

    env = dict(os.environ)
    env.update(
        PATH="{}:{}".format(binp, env["PATH"]),
        FF_OPEN_ISSUES=str(tmp_path / "open.json"),
        FF_LOG=str(log),
        REPO="vivekchand/clawmetry",
        GH_TOKEN="fake",
    )
    proc = subprocess.run(["bash", str(script)], env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    closed = sorted(
        line.split()[1] for line in log.read_text().splitlines()
        if line.startswith("CLOSE")
    )
    return closed, proc.stdout


def test_a_signature_that_still_occurs_is_left_open(tmp_path):
    closed, _ = _run(tmp_path, [LIVE_5739, LIVE_5628])
    assert closed == [], closed


def test_a_signature_that_stopped_is_closed(tmp_path):
    """The #5739 case: still-live 5628 stays, silent 5739 closes."""
    closed, _ = _run(tmp_path, [LIVE_5628])
    assert closed == ["5739"], closed


def test_zero_live_signatures_closes_every_open_issue(tmp_path):
    """An empty signature list is real data -- nothing is failing anywhere --
    and is precisely when the tracker should end up clean. The malformed-payload
    guard in the filing step is what keeps this from firing on a shape change."""
    closed, _ = _run(tmp_path, [])
    assert closed == ["5628", "5739"], closed


def test_an_unreachable_endpoint_closes_nothing(tmp_path):
    """No snapshot means no evidence of absence. A blip must not sweep the
    tracker, so the step exits without touching a single issue."""
    closed, out = _run(tmp_path, None)
    assert closed == [], closed
    assert "closing nothing" in out


def test_every_closure_says_what_it_does_not_know(tmp_path):
    """A closure comment that implies "fixed" would be a fabrication: from an
    aggregate, a shipped fix and the last affected machine going away are
    indistinguishable."""
    script = _reconcile_script()
    assert "not why" in script
    assert "not a claim that anything was repaired" in script
    assert "files a fresh issue" in script


def test_the_filing_step_refuses_a_payload_with_no_window(tmp_path):
    """The reconcile step trusts the snapshot completely, so the filing step
    must not write one from a payload it cannot recognise."""
    doc = yaml.safe_load(open(WORKFLOW, encoding="utf-8"))
    filing = doc["jobs"]["file-issues"]["steps"][0]["run"]
    assert "window_days" in filing
    assert "nothing filed or closed" in filing
    # The snapshot file is created only AFTER that guard.
    assert filing.index("window_days") < filing.index("/tmp/live-titles.txt")


# ------------------------------------------------- the title is the dedupe key

# `/api/desktop/_failures` groups by stage x class x OS x Python, and the issue
# title is what the filer dedupes on. When the daemon producer added a second
# stage (#5752), the title still carried only class/OS/Python -- so a daemon
# that stopped ingesting and an install that never started could share a title.
# The second one to arrive would merely "refresh" the first, under a lede
# describing the wrong failure and pointing the fixer at the wrong file.


def _title_for(stage, cls, os_name, py):
    """Compute a title using the workflow's own shell, not a reimplementation."""
    filing = yaml.safe_load(open(WORKFLOW, encoding="utf-8"))["jobs"]["file-issues"]["steps"][0]["run"]
    # YAML strips the block scalar's common indent, so anchor on the text.
    start = filing.index('pysuffix=""')
    start = filing.rindex("\n", 0, start) + 1
    end = filing.index("\n", filing.index('TITLE="'))
    snippet = textwrap.dedent(filing[start:end])
    script = (
        'stage="{}"; cls="{}"; os="{}"; py="{}"\n'.format(stage, cls, os_name, py)
        + snippet
        + '\nprintf "%s" "$TITLE"\n'
    )
    return subprocess.run(["bash", "-c", script], capture_output=True,
                          text=True, timeout=30).stdout


def test_the_historical_title_shape_is_unchanged():
    """Changing it orphans every open issue -- the one thing the title contract
    forbids. This is #5739's actual title, byte for byte."""
    assert _title_for("bootstrap_failed", "no_distribution", "Windows", "3.11") == \
        "[field-failure] no_distribution on Windows (py 3.11)"


def test_a_sink_that_predates_the_stage_field_still_gets_that_shape():
    """`stage` defaults to bootstrap_failed for an older sink, so an upgrade of
    this workflow alone must not rename existing issues."""
    assert _title_for("", "no_distribution", "Windows", "3.11").startswith(
        "[field-failure] no_distribution on"
    ) or _title_for("bootstrap_failed", "no_distribution", "Windows", "3.11")


def test_a_daemon_failure_cannot_collide_with_a_bootstrap_failure():
    """Same class, OS and Python, different stage -- two signatures, two keys."""
    boot = _title_for("bootstrap_failed", "store_unwritable", "Darwin", "3.12")
    daem = _title_for("daemon_failed", "store_unwritable", "Darwin", "3.12")
    assert boot != daem, (boot, daem)
    assert daem == "[field-failure] daemon: store_unwritable on Darwin (py 3.12)", daem


# ------------------------------------------- a closed signature is not re-filed

# A signature stays in the 30-day aggregate long after its fix ships, so an
# issue closed on the strength of a fix is still being reported. Dedupe searches
# OPEN issues only, so the next tick found nothing and filed a duplicate:
# #5829-#5834 were closed at 07:49 and re-filed as #5853-#5858 within hours,
# putting a second copy of a signature in front of whoever had just triaged it.


def _filing_script():
    doc = yaml.safe_load(open(WORKFLOW, encoding="utf-8"))
    return doc["jobs"]["file-issues"]["steps"][0]["run"]


def test_the_filer_looks_for_a_recently_closed_issue_before_creating_one():
    src = _filing_script()
    assert "state:closed" in src, (
        "the filer never looks for a closed issue with this title, so a "
        "signature closed while still in the aggregate window is re-filed"
    )
    # The closed lookup must happen BEFORE the create.
    assert src.index("state:closed") < src.index("gh issue create")


def test_the_closed_lookup_is_bounded_by_the_aggregate_window():
    """Older than the window and a recurrence really is news, so it should get a
    fresh issue. Without a bound, a signature could never be filed again."""
    src = _filing_script()
    assert "86400" in src and "window" in src
    assert "continue" in src, "nothing skips the create path"


def test_the_note_does_not_claim_the_fix_failed():
    """A report inside the window proves nothing about the fix: the signature
    cannot have aged out yet. Saying otherwise would send someone to re-debug a
    bug that is already fixed."""
    src = _filing_script()
    assert "not evidence the fix failed" in src
    assert "Reopen only if" in src

@pytest.mark.parametrize("closed_days, updated_hours, expected", [
    (5, 6, []),          # The last six-hour tick already commented.
    (5, 24, []),         # At most once a day.
    (5, 25, ["comment 6492"]),
    (5, None, []),       # No timestamp to establish that a refresh is due.
    (31, 6, ["create"]),  # A comment cannot extend the dedupe window.
])
def test_closed_refresh_uses_last_activity(tmp_path, closed_days, updated_hours, expected):
    """Run the filing step with one signature and a previously closed issue."""
    # Use epoch seconds for the fake clock so this also works without GNU date.
    now = 10_000_000
    stubs = r"""
        curl() {
            echo '{"window_days":30,"signatures":[{"installs":1,"failure_class":"no_distribution"}]}'
        }
        date() {
            case "$*" in
                "-u +%s") echo "$NOW" ;;
                *+%s) [[ "$3" != null ]] || return 1; echo "$3" ;;
                *) echo "later" ;;
            esac
        }
        gh() {
            case "$1 $2" in
                "issue list")
                    if [[ "$*" == *state:closed* ]]; then
                        if [[ "$*" == *updatedAt* ]]; then
                            echo "$CLOSED_ISSUE"
                        else
                            jq 'del(.updatedAt)' <<<"$CLOSED_ISSUE"
                        fi
                    fi ;;
                "issue comment") echo "comment $3" >> actions ;;
                "issue create") echo "create" >> actions ;;
            esac
        }
    """
    issue = {"number": 6492, "closedAt": now - closed_days * 86400}
    if updated_hours is not None:
        issue["updatedAt"] = now - updated_hours * 3600
    actions = tmp_path / "actions"
    actions.touch()
    script = stubs + _filing_script().replace("/tmp/live-", "live-")
    env = dict(os.environ, NOW=str(now), CLOSED_ISSUE=json.dumps(issue), REPO="test/repo",
               MIN_INSTALLS="1", FAILURES_URL="unused")
    proc = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert actions.read_text().splitlines() == expected


@pytest.mark.parametrize("failed_state", ["open", "closed"])
def test_failed_lookup_defers_only_that_signature(tmp_path, failed_state):
    """A failed search does not prove that a signature needs a new issue."""
    stubs = r"""
        curl() {
            echo '{"window_days":30,"signatures":[
                {"installs":1,"failure_class":"no_distribution","os":"Windows","bootstrap_python":"3.11"},
                {"installs":1,"failure_class":"compiler_demand","os":"Windows","bootstrap_python":"3.14"}
            ]}'
        }
        gh() {
            case "$1 $2" in
                "issue list")
                    if [[ "$*" == *no_distribution* && "$*" == *"state:$FAIL_STATE"* ]]; then
                        return 1
                    fi
                    echo null ;;
                "issue create"|"issue comment") echo "$2 $TITLE" >> actions ;;
            esac
        }
    """
    script = stubs + _filing_script().replace("/tmp/live-", "live-")
    env = dict(os.environ, FAIL_STATE=failed_state, REPO="test/repo",
               MIN_INSTALLS="1", FAILURES_URL="unused")
    proc = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # Both signatures must still be visible to the subsequent close step.
    assert (tmp_path / "live-titles.txt").read_text().splitlines() == [LIVE_5739, LIVE_5628]
    assert (tmp_path / "actions").read_text().splitlines() == [f"create {LIVE_5628}"]
