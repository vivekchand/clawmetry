#!/usr/bin/env python3
"""Audit every declared Python dependency file for known advisories.

Until now the "Python dependency audit" job ran exactly one command:

    pip-audit --requirement requirements.txt --strict

That audits the dashboard's own runtime range set and nothing else. Everything
else this repository declares in Python went unscanned:

  * the 34 hash-pinned sets in `.github/requirements/`, which are what the CI
    jobs actually install -- the scanners, the test harnesses, the release
    publisher, the pip bootstraps;
  * `deploy/self-hosted/otel-requirements.txt`, the OTLP decoder baked into the
    PUBLISHED, SIGNED self-hosted server image. That one is not CI-only: an
    advisory there ships to whoever runs that image.

Dependabot opens version bumps for those directories, so they do not freeze.
But a version bump is not an advisory gate: Dependabot proposes, a human
merges, and nothing in CI ever said "this pinned closure is named by a
published advisory". A `--require-hashes` pin is a guarantee about provenance,
not about soundness, and the two are easy to confuse precisely because the pin
looks so deliberate.

This script closes that: it audits every declared file, and it reports three
outcomes per file rather than one bit.

  CLEAN        pip-audit read the closure and found nothing.
  ACCEPTED     pip-audit found only advisories declared in
               `.github/requirements/audit-acceptance.json` for that file --
               pins sitting at the last release installable on the interpreter
               their job runs, where every fix needs a newer Python.
  UNAUDITABLE  pip-audit could get no verdict for the file on this runner at
               all.
               Declared ones are reported every run and never counted as
               clean. An UNDECLARED one FAILS.

That last rule is the point of the exercise and the reason it is a script
rather than a shell loop. `pip-audit || true` over 36 files renders a scanner
outage, a Requires-Python wall and a missing system library as a green check,
which is the exact failure clawmetry-cloud #2546, clawmetry-pro #204 and
clawmetry-pro #300 were each filed for. A file with no verdict is a gap in
coverage and says so out loud.

A file is audited once per interpreter band it serves, not once per runner.
pip-audit resolves environment markers against the interpreter executing it,
and this audit runs on 3.11 alone -- so every `python_full_version < '3.10'`
pin was dropped from the closure before an advisory database was queried, and
the file reported CLEAN for a band nothing had looked at. See HIDDEN_BANDS.

Exit status is 0 only when every file is CLEAN, ACCEPTED, or declared
UNAUDITABLE. Any undeclared advisory, any undeclared resolve failure, and any
acceptance that no longer describes the tree exits 1.
"""

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACCEPTANCE_PATH = os.path.join(".github", "requirements", "audit-acceptance.json")

# The declared Python dependency surface, in audit order.
#
# `requirements.txt` carries RANGES and is audited with a full transitive
# resolve, because the question it answers is "what does `pip install
# clawmetry` get a user today" -- auditing it --no-deps would describe the
# three direct names and miss the tree under them.
#
# Every other file is a `--require-hashes` set, which is already a complete
# resolved closure: the installer refuses anything not listed. Those are
# audited `--no-deps --disable-pip`, so the audit measures the artifacts the
# job installs rather than re-resolving a tree the job will never see. Both
# flags are needed -- see run_pip_audit, where `--no-deps` on its own still
# leaves pip-audit re-resolving the file through pip.
RANGE_FILES = (
    "requirements.txt",
    # The desktop shell's build/dev set and the LangGraph OTLP recipe users
    # copy. Both name versions without hashes, so neither is a closure: a
    # transitive resolve is what reaches the tree underneath them.
    os.path.join("desktop", "requirements-dev.txt"),
    os.path.join("examples", "otel", "langgraph", "requirements.txt"),
    os.path.join("examples", "otel", "support-bot", "requirements.txt"),
)
PINNED_GLOBS = (
    os.path.join(".github", "requirements", "*.txt"),
    # The interpreter-ceilinged sets. These live in their own directory so
    # Dependabot can be told their ceiling without that ignore also freezing
    # the same name in the 3.11-resolved sets beside them; see
    # `.github/requirements/py39/ci-lint-verify.txt`. The audit covers them
    # exactly as it covers the directory above -- a set that moved out of
    # Dependabot's default stream must not also move out of the advisory gate.
    os.path.join(".github", "requirements", "py39", "*.txt"),
    # Both halves of the published, signed self-hosted image: the OTLP decoder
    # and clawmetry's own runtime deps (#6269). These are the only files in
    # this audit whose advisories reach a user machine rather than a runner.
    os.path.join("deploy", "self-hosted", "*requirements.txt"),
)

_NOT_A_REQUIREMENTS_FILE = ("audit-acceptance.json",)

# The interpreter bands this audit must cover BEYOND the one it runs on.
#
# pip-audit evaluates a requirement's environment markers against the
# interpreter executing it, and this audit runs on exactly one: 3.11, pinned by
# `python-version: "3.11"` in supply-chain.yml's "Python dependency audit" job.
# A pin guarded by `python_full_version < '3.10'` is therefore dropped from the
# closure before any advisory database is queried -- so the file printed CLEAN
# for a band the audit had not looked at. The pin is still installed: ci.yml's
# matrix has a 3.9 cell, and `python_requires` is ">=3.8".
#
# That gap is not hypothetical, and it has a tell. In every set serving both
# bands, the 3.10+ pin was patched and the 3.9 pin beside it was left behind --
# because only one of the two was ever measured. ci-api-tests.txt pinned
# urllib3 2.8.0 for 3.10+, the release that fixes five advisories, next to
# urllib3 2.6.3 for 3.9, which is named by all five.
#
# So a file's advisory surface is the UNION over the bands it serves, and each
# band is measured rather than only the runner's.
#
# Only the INTERPRETER is varied here. Platform markers stay as the runner's,
# so a `sys_platform == "win32"` pin remains out of scope exactly as the note
# in run_pip_audit describes -- a separate gap, on a separate axis, and one no
# pin in this tree currently hides an advisory behind.
HIDDEN_BANDS = (
    ("py39", {"python_version": "3.9", "python_full_version": "3.9.23"}),
)

# One `name==version` pin, with the environment marker that guards it. Written
# against the shape these files actually use: a trailing `\` continuation
# before the --hash lines, and the marker between the version and that slash.
_MARKER_PIN_RE = re.compile(r"^([A-Za-z0-9._-]+)\s*==\s*([A-Za-z0-9._+!-]+)$")


def marker_pins(text):
    """[(name, version, marker_or_None)] for every `==` pin in a pin file."""
    pins = []
    for raw in text.splitlines():
        line = raw.split("#")[0].strip()
        if line.endswith("\\"):
            line = line[:-1].strip()
        if not line or line.startswith("-"):
            continue
        spec, _, marker = line.partition(";")
        match = _MARKER_PIN_RE.match(spec.strip())
        if match:
            pins.append((match.group(1), match.group(2), marker.strip() or None))
    return pins


def hidden_band_pins(rel, root=REPO_ROOT, bands=HIDDEN_BANDS, runner=None):
    """{band: [(name, version)]} for pins this runner drops but a band keeps.

    Deliberately returns only what the runner's own pass did NOT measure: a
    pin with no marker, or one this interpreter also keeps, is already in that
    pass's closure, and auditing it twice would only double-count it.

    That makes the answer RELATIVE to the interpreter asking, which is the
    whole point but also a trap for anything testing it. `runner` overrides
    the baseline the bands are compared against -- what this interpreter is
    taken to keep already -- so a caller can ask the question for a fixed
    interpreter instead of for whatever one happens to be running. ci.yml's
    "Syntax & Lint" job runs on 3.9, where the py39 band is hidden from
    nothing and {} is the correct answer; the guard test pins the baseline to
    the audit job's own 3.11 rather than asserting against the host.

    Only the keys given are overridden: `Marker.evaluate` overlays its
    argument on the real environment, so a baseline naming just the
    interpreter keeps this runner's real platform.
    """
    from packaging.markers import Marker

    with open(os.path.join(root, rel)) as handle:
        pins = marker_pins(handle.read())
    found = {}
    for band, environment in bands:
        extra = []
        for name, version, marker in pins:
            if marker is None:
                continue
            # A marker that will not parse or evaluate is deliberately NOT
            # swallowed here. It hides a pin, and nothing can tell which pin
            # without evaluating it, so it propagates to run_band_audit and
            # the file lands in NO VERDICT rather than quietly losing one.
            parsed = Marker(marker)
            kept_in_band = parsed.evaluate(environment)
            kept_by_runner = parsed.evaluate(runner) if runner else parsed.evaluate()
            if kept_in_band and not kept_by_runner:
                extra.append((name, version))
        if extra:
            found[band] = extra
    return found


def run_band_audit(rel, root=REPO_ROOT):
    """Audit the pins a supported band keeps and this runner drops.

    Same (reported, error) shape as run_pip_audit, so classify() needs no new
    branch: a band's advisories are the file's advisories, and the acceptance
    file is already keyed per file.

    The generated input carries bare `name==version` lines with the markers
    already resolved, and no hashes. That is the whole of what pip-audit reads
    under `--no-deps --disable-pip`, and the file is an audit input that is
    never installed -- the provenance guarantee stays with the real pin set.
    """
    try:
        bands = hidden_band_pins(rel, root=root)
    except Exception as exc:  # marker it could not parse or evaluate
        return None, "could not resolve environment markers: %s" % exc

    reported = set()
    for band, pins in sorted(bands.items()):
        with tempfile.TemporaryDirectory() as tmp:
            generated = os.path.join(tmp, "%s.%s.txt" % (os.path.basename(rel), band))
            with open(generated, "w") as handle:
                handle.write(
                    "# Generated by scripts/audit_python_pins.py.\n"
                    "# The %s-visible pins of %s, markers resolved.\n"
                    "# Audit input only -- never installed.\n" % (band, rel)
                )
                for name, version in pins:
                    handle.write("%s==%s\n" % (name, version))
            found, error = run_pip_audit(generated, False, root=root)
            if error is not None:
                return None, "%s band (%d pins): %s" % (band, len(pins), error)
            reported |= found
    return reported, None



def discover(root=REPO_ROOT):
    """Return [(relpath, resolve_deps)] for every file this audit covers."""
    found = []
    for rel in RANGE_FILES:
        if os.path.isfile(os.path.join(root, rel)):
            found.append((rel, True))
    seen = {rel for rel, _ in found}
    for pattern in PINNED_GLOBS:
        for abspath in sorted(glob.glob(os.path.join(root, pattern))):
            rel = os.path.relpath(abspath, root).replace(os.sep, "/")
            if os.path.basename(rel) in _NOT_A_REQUIREMENTS_FILE:
                continue
            if rel not in seen:
                seen.add(rel)
                found.append((rel, False))
    return found


def load_acceptance(root=REPO_ROOT):
    with open(os.path.join(root, ACCEPTANCE_PATH)) as handle:
        data = json.load(handle)
    accepted = {}
    for rel, entries in (data.get("accepted_advisories") or {}).items():
        for entry in entries:
            for ident in entry["ids"]:
                accepted.setdefault(rel, set()).add((entry["package"].lower(), ident))
    unauditable = dict(data.get("unauditable") or {})
    return accepted, unauditable, data


def run_pip_audit(rel, resolve_deps, root=REPO_ROOT):
    """Return (reported, error). `reported` is a set of (package, advisory id)."""
    cmd = [
        sys.executable, "-m", "pip_audit",
        "--requirement", rel,
        "--format", "json",
        "--progress-spinner", "off",
    ]
    if not resolve_deps:
        # `--no-deps` alone does NOT stop pip-audit shelling out to pip. It
        # builds a throwaway virtualenv and runs `pip install --dry-run -r
        # <file>` to enumerate the closure, and only `--disable-pip` takes
        # that path out (pip_audit._dependency_source.requirement: the
        # pre-resolved branch is gated on `self._disable_pip`). The install it
        # attempts is a RESOLVING one -- no `--no-deps` reaches pip itself --
        # so pip re-derives every pinned package's metadata and enforces the
        # `==` pins its dependencies declare.
        #
        # That is the wrong question to ask of these files, and it is also a
        # question three of them cannot answer:
        #
        #   * a complete `--require-hashes` closure that is installed
        #     `--no-deps` may legitimately carry a version ABOVE what one of
        #     its own members declares -- that is how the security floors in
        #     ci-litellm-proxy.txt work, and it is what its header documents.
        #     Re-resolving it reports ResolutionImpossible, which is a fact
        #     about a tree the job never installs.
        #   * a closure missing one transitive name fails `--require-hashes`
        #     wholesale rather than for that name (release-publish.txt).
        #   * a set pinned above the audit runner's interpreter, or one whose
        #     sdist needs absent system libraries, cannot be resolved here at
        #     all (windows-enterprise-tls.txt, desktop-bundle.txt).
        #
        # Each of those surfaced as NO VERDICT or UNAUDITABLE -- an advisory
        # gap wearing a resolve error. With `--disable-pip` pip-audit reads the
        # pinned versions straight out of the file and queries the advisory
        # databases for exactly those artifacts, which is the set the job
        # installs. Environment markers are still honoured, so a `sys_platform
        # == "win32"` pin is skipped on this Linux runner the same way a
        # successful resolve here would have skipped it.
        cmd.extend(("--no-deps", "--disable-pip"))
    proc = subprocess.run(
        cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        # No parsable report means no verdict, whatever the exit status was.
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return None, " / ".join(tail[-3:])[:600] or "pip-audit produced no report"
    reported = set()
    skipped = []
    for dep in payload.get("dependencies", []):
        if dep.get("skip_reason"):
            # The old single-file step passed `--strict`, which fails when
            # pip-audit cannot audit a dependency it resolved. Keeping that
            # guarantee matters more here than it did there: a closure where
            # one name was silently skipped is a partial verdict wearing a
            # clean one. Reported as an error so the file lands in NO VERDICT
            # rather than CLEAN.
            skipped.append("%s (%s)" % (dep.get("name"), dep["skip_reason"]))
            continue
        for vuln in dep.get("vulns", []):
            reported.add((dep["name"].lower(), vuln["id"]))
    if skipped:
        return None, "pip-audit skipped %d dependency/dependencies: %s" % (
            len(skipped), ", ".join(skipped[:5])
        )
    return reported, None


# Statuses. CLEAN/ACCEPTED pass; UNAUDITABLE passes but is reported on every
# run; NO_VERDICT and FINDINGS fail.
CLEAN = "CLEAN"
ACCEPTED = "ACCEPTED"
UNAUDITABLE = "UNAUDITABLE"
NO_VERDICT = "NO VERDICT"
FINDINGS = "FINDINGS"


def classify(rel, reported, error, accepted, unauditable):
    """Decide one file's outcome. Pure, so the rules are testable without pip.

    Returns (status, note, failure_or_None). The rule that matters is the
    second branch: a file with no verdict and no declaration FAILS, because a
    scanner that could not run must never look like a scanner that found
    nothing.
    """
    declared_unauditable = rel in unauditable

    if error is not None:
        if declared_unauditable:
            return UNAUDITABLE, unauditable[rel]["reason"], None
        return NO_VERDICT, error, (
            "%s: pip-audit could not resolve this file, so it has no advisory "
            "verdict. If that is expected on this runner, declare it under "
            "`unauditable` in %s with the measured reason. Do not let it pass "
            "as clean.\n    %s" % (rel, ACCEPTANCE_PATH, error)
        )

    if declared_unauditable:
        return CLEAN, "declared unauditable, but resolved", (
            "%s is declared `unauditable` in %s, but pip-audit resolved it on "
            "this runner. Remove the declaration so the file is audited for "
            "real." % (rel, ACCEPTANCE_PATH)
        )

    undeclared = sorted(reported - accepted.get(rel, set()))
    if undeclared:
        detail = ", ".join("%s %s" % (pkg, ident) for pkg, ident in undeclared)
        return FINDINGS, "%d undeclared" % len(undeclared), (
            "%s: %d undeclared advisory/advisories: %s\n    Fix the pin if a fix "
            "is installable on the interpreter this file serves. If it is not, "
            "declare it under `accepted_advisories` in %s with the measured "
            "reason, and write the long form in the pin file's header."
            % (rel, len(undeclared), detail, ACCEPTANCE_PATH)
        )
    if reported:
        return ACCEPTED, "%d declared, 0 new" % len(reported), None
    return CLEAN, "", None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list", action="store_true",
        help="print the files this audit covers and exit, without auditing",
    )
    args = parser.parse_args()

    files = discover()
    accepted, unauditable, _ = load_acceptance()

    if args.list:
        for rel, resolve_deps in files:
            mode = "resolve-deps" if resolve_deps else "no-deps"
            print("%-56s %s" % (rel, mode))
        return 0

    failures = []
    rows = []

    banded = 0
    for rel, resolve_deps in files:
        reported, error = run_pip_audit(rel, resolve_deps)
        # A pinned set serves every interpreter band its markers name, and this
        # runner is only one of them. Fold the bands it drops into the same
        # file's verdict, so an advisory reachable on 3.9 cannot pass as clean
        # because the audit happened to run on 3.11.
        if error is None and not resolve_deps:
            extra, band_error = run_band_audit(rel)
            if band_error is not None:
                reported, error = None, band_error
            elif extra:
                reported = reported | extra
                banded += 1
        status, note, failure = classify(
            rel, reported, error, accepted, unauditable
        )
        rows.append((status, rel, note))
        if failure:
            failures.append(failure)

    width = max(len(rel) for _, rel, _ in rows)
    print(
        "Python dependency audit -- %d declared files, %d with pins audited in "
        "an interpreter band this runner does not itself resolve (%s)\n"
        % (len(rows), banded, ", ".join(band for band, _ in HIDDEN_BANDS))
    )
    for status, rel, note in rows:
        print("  %-12s %-*s %s" % (status, width, rel, note))

    counts = {}
    for status, _, _ in rows:
        counts[status] = counts.get(status, 0) + 1
    print("\n" + "  ".join("%s=%d" % kv for kv in sorted(counts.items())))

    if failures:
        print("\n%d problem(s):\n" % len(failures))
        for failure in failures:
            print("  - %s\n" % failure)
        return 1

    print("\nEvery declared Python dependency file has a verdict.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
