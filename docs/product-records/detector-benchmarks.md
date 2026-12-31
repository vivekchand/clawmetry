# Detector benchmark harness (REQ-EVD-BENCH-001)

## Requirement

ClawMetry's detectors ship with hand-pinned recall figures inside one test
file (REQ-GOV-PIJ-001 measured the prompt-injection signatures on public
samples in September 2026 and pinned the results, misses included). Those
numbers are the honest baseline for every later improvement, but today
they exist only as assertions: a reader cannot re-run them, cannot see
the full confusion matrix, and cannot compare a future classifier against
the signatures on the same corpus.

A reproducible harness runs the current detector code against the
labelled corpora the repo already pins, and emits a machine-readable
report (JSON) plus a short markdown summary: per-detector confusion at
the operating point, recall at fixed false-positive rates where the
detector produces a score, and per-family recall where the corpus has
families. The baseline it publishes is the real one, including the bad
numbers: AgentDojo `direct` and `ignore_previous` at 0 of 27, the deepset
split at 3 of 60.

Non-goals: no new detector behaviour, no threshold tuning to make the
numbers prettier, no external benchmark downloads at run time, no
accuracy claim beyond what the report measures on the named corpora.

## Blueprint

`clawmetry/detector_benchmarks.py` is the harness. It imports the live
detectors (`prompt_injection.scan_text`, `detectors.stuck_loop`) so the
report always measures the code that ships, never a copy of it.

- Prompt-injection signatures are scored by the count of distinct
  signatures a text matches. The operating point is the shipped one
  (one or more signatures). The score also supports a threshold sweep,
  reported as recall at fixed false-positive rates of 1, 5 and 10
  percent. The corpus is the pinned fixture
  `tests/fixtures/prompt_injection/public_samples.json`: AgentDojo and
  garak attack texts as positives, the deepset test split by its own
  labels (60 positive, 56 negative).
- Stuck-loop detection is binary, so the harness reports its confusion
  at the operating point over a small labelled session corpus
  (`tests/fixtures/detectors/loop_cases.json`) built from the event
  shapes the detector tests already use: identical repeats, an n-gram
  cycle, argument-perturbed repeats, changing search queries, varied
  file reads, a normal working session, and retries that end in
  progress. The perturbed cases are labelled as loops the current code
  is expected to miss; the report says so instead of hiding them.

`scripts/benchmark_detectors.py` is the command line entry point. It
prints the markdown summary and, with `--out-dir`, writes the JSON and
markdown reports. The first measured baseline is committed at
`docs/benchmarks/detector-baseline.json` and
`docs/benchmarks/detector-baseline.md` so the numbers are readable
without running anything.

## Tests

`tests/test_detector_benchmarks.py`: the harness reproduces the pinned
injection numbers exactly (AgentDojo families, garak total, deepset
confusion), the recall-at-FPR sweep is monotone and bounded, the loop
corpus is scored case by case with the two perturbed cases recorded as
misses, and the markdown summary carries the headline figures.
