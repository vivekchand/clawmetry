#!/usr/bin/env python3
"""Run the detector benchmark harness (REQ-EVD-BENCH-001).

Prints the markdown summary to stdout. With --out-dir, also writes the
machine-readable report (detector-benchmarks.json) and the summary
(detector-benchmarks.md) into that directory.

    python3 scripts/benchmark_detectors.py [--out-dir DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import detector_benchmarks as bench  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=None,
                        help="also write detector-benchmarks.json/.md here")
    parser.add_argument("--injection-corpus", default=bench.DEFAULT_INJECTION_CORPUS)
    parser.add_argument("--loop-corpus", default=bench.DEFAULT_LOOP_CORPUS)
    args = parser.parse_args(argv)

    report = bench.run_all(args.injection_corpus, args.loop_corpus)
    summary = bench.render_markdown(report)
    if args.out_dir:
        os.makedirs(args.out_dir, exist_ok=True)
        with open(os.path.join(args.out_dir, "detector-benchmarks.json"),
                  "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, sort_keys=True)
            fh.write("\n")
        with open(os.path.join(args.out_dir, "detector-benchmarks.md"),
                  "w", encoding="utf-8") as fh:
            fh.write(summary)
    sys.stdout.write(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
